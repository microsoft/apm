"""Byte-bound lock projection on the replay hit path (#6338, PR 2 of 3).

A hit reads the lock fields it needs from a JSON projection inside the record,
bound to the exact lock bytes and keyed like the record; any mismatch falls back
to parsing the YAML lock. Every deployed file and package copy is still re-hashed:
each tamper case misses with the projection present.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path

import pytest
import yaml

from apm_cli.install import lock_projection, verdict_record
from tests.integration import test_verdict_record as _cells
from tests.integration.test_verdict_record import _BODY, _REL, _home, _record, _snapshot

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I2")]

# The record cells' project and per-test build identity fixtures.
project = _cells.project
_fresh_build_identity = _cells._fresh_build_identity


def _projection(project: Path) -> str | None:
    record = json.loads(verdict_record._record_path(project).read_text(encoding="utf-8"))
    return record.get(lock_projection.FIELD)


def _set_projection(project: Path, value: str | None) -> None:
    path = verdict_record._record_path(project)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.pop(lock_projection.FIELD)
    if value is not None:
        record[lock_projection.FIELD] = value
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture
def yaml_loads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count YAML parses (the projection's whole point is to skip them on a hit)."""
    calls: list[int] = []
    real = yaml.load

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(yaml, "load", counting)
    return calls


def test_a_hit_reads_the_projection_and_never_parses_the_yaml_lock(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _record()
    capsys.readouterr()
    assert _projection(project)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the hit parsed the YAML lock")

    monkeypatch.setattr(yaml, "load", refuse)
    before = _snapshot(project, _home(project))

    assert verdict_record.replay(["install"]) is True
    assert "up to date in " in capsys.readouterr().out
    assert _snapshot(project, _home(project)) == before


def _rebind(project: Path, lock_text: bytes, lock: dict) -> None:
    """A correctly keyed projection, bound to *lock_text* (not necessarily the lock)."""
    key = verdict_record._key(create=False)
    assert key is not None
    tag = hmac.new(key, lock_text, hashlib.sha256).hexdigest()[:16]
    _set_projection(project, lock_projection.encode(key, tag, lock))


@pytest.mark.parametrize("mismatch", ["absent", "changed byte", "truncated", "another lock"])
def test_a_projection_not_bound_to_the_lock_bytes_falls_back_to_the_yaml_lock(
    project: Path, capsys, yaml_loads: list[int], mismatch: str
) -> None:
    _record()
    capsys.readouterr()
    raw = _projection(project)
    lock_text = (project / "apm.lock.yaml").read_bytes()
    lock = yaml.safe_load(lock_text)
    if mismatch == "absent":
        _set_projection(project, None)
    elif mismatch == "changed byte":
        _set_projection(project, raw[:-2] + chr(ord(raw[-2]) ^ 1) + raw[-1:])
    elif mismatch == "truncated":
        _set_projection(project, raw[: len(raw) // 2])
    else:
        _rebind(project, lock_text + b"# another lock\n", lock)
    yaml_loads.clear()

    assert verdict_record.replay(["install"]) is True
    assert yaml_loads, "the hit must parse the YAML lock when the projection is not bound"
    assert "up to date in " in capsys.readouterr().out


def test_a_keyed_projection_of_another_version_is_a_strict_miss(
    project: Path, capsys, yaml_loads: list[int]
) -> None:
    """#6824 (QL): a correctly keyed projection of another VERSION (here a newer apm's)
    is a miss, never a YAML fallback: the full run re-records at this VERSION."""
    _record()
    capsys.readouterr()
    raw = _projection(project)
    version = lock_projection.VERSION
    payload = raw.partition("\n")[2].replace(f'"v":{version}', f'"v":{version + 1}')
    assert payload != raw.partition("\n")[2]
    key = verdict_record._key(create=False)
    _set_projection(project, lock_projection._mac(key, payload.encode()) + "\n" + payload)
    yaml_loads.clear()

    assert verdict_record.replay(["install"]) is False, "another version's projection hit"
    assert not yaml_loads, "a version mismatch fell back to the YAML lock"
    assert capsys.readouterr().out == ""


def test_a_forged_projection_that_drops_a_file_never_skips_its_hash(project: Path, capsys) -> None:
    """A projection whose MAC does not match is ignored, so the YAML lock's hash wins."""
    _record()
    capsys.readouterr()
    tag, _, payload = _projection(project).partition("\n")
    forged = payload.replace(_REL, ".github/prompts/elsewhere.prompt.md")
    _set_projection(project, tag + "\n" + forged)
    (project / _REL).write_bytes(b"# tampered\n")

    assert verdict_record.replay(["install"]) is False
    assert capsys.readouterr().out == ""


def _same_size_same_mtime(project: Path) -> None:
    target = project / _REL
    stat = target.stat()
    target.write_bytes(_BODY[:-2] + b"X\n")
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert target.stat().st_size == stat.st_size


@pytest.mark.parametrize(
    "tamper", ["changed byte", "truncation", "missing file", "same size and mtime", "lock edit"]
)
def test_every_tamper_case_misses_with_the_projection_present(
    project: Path, capsys, tamper: str
) -> None:
    _record()
    capsys.readouterr()
    assert _projection(project)
    target = project / _REL
    if tamper == "changed byte":
        target.write_bytes(bytes([_BODY[0] ^ 1]) + _BODY[1:])
    elif tamper == "truncation":
        target.write_bytes(_BODY[:3])
    elif tamper == "missing file":
        target.unlink()
    elif tamper == "same size and mtime":
        _same_size_same_mtime(project)
    else:
        with (project / "apm.lock.yaml").open("a", encoding="utf-8") as handle:
            handle.write("# edited\n")

    assert verdict_record.replay(["install"]) is False
    assert capsys.readouterr().out == ""


def test_a_same_size_same_mtime_edit_misses_with_the_lock_tag_still_matching(
    project: Path, capsys, yaml_loads: list[int]
) -> None:
    """The hash check itself catches it: the lock and projection are untouched."""
    _record()
    capsys.readouterr()
    _same_size_same_mtime(project)
    yaml_loads.clear()

    assert verdict_record.replay(["install"]) is False
    assert capsys.readouterr().out == ""
    assert not yaml_loads  # the projection served, and the re-hash still refused


def test_a_replay_from_the_projection_is_byte_identical_to_one_from_the_yaml_lock(
    project: Path, capsys
) -> None:
    _record()
    capsys.readouterr()
    assert verdict_record.replay(["install"]) is True
    from_projection = capsys.readouterr()
    _set_projection(project, None)
    assert verdict_record.replay(["install"]) is True
    from_yaml = capsys.readouterr()

    elapsed = verdict_record._ELAPSED_RE
    assert elapsed.sub("", from_projection.out) == elapsed.sub("", from_yaml.out)
    assert from_projection.err == from_yaml.err


class _Reads(dict):
    """A lock mapping that records every field read."""

    def __init__(self, data: dict, seen: set[str]) -> None:
        super().__init__(data)
        self._seen = seen

    def get(self, name, default=None):
        self._seen.add(name)
        return super().get(name, default)

    def __getitem__(self, name):
        self._seen.add(name)
        return super().__getitem__(name)


def test_the_projection_carries_every_lock_field_the_replay_reads(project: Path) -> None:
    lock = yaml.safe_load((project / "apm.lock.yaml").read_bytes())
    top: set[str] = set()
    rows: set[str] = set()
    tracked = _Reads(lock, top)
    tracked["dependencies"] = [_Reads(row, rows) for row in lock["dependencies"]]

    verdict_record._deployed_rels(tracked)
    assert verdict_record._deployed_intact(project, tracked) is True

    assert top <= {*lock_projection.TOP_FIELDS, "dependencies"}
    assert rows <= set(lock_projection.ROW_FIELDS)
    assert (
        lock_projection.project(lock)["dependencies"][0].keys()
        == rows & lock.get("dependencies")[0].keys()
    )


def test_a_run_that_verified_the_projection_records_it_without_parsing_the_lock_again(
    project: Path, capsys, yaml_loads: list[int]
) -> None:
    """The record-writing run reuses the projection its hit verified (count budget):
    it parses the lock once fewer than a run that verified nothing."""
    _record()
    yaml_loads.clear()
    _record()  # no hit in between: the writer projects the lock itself
    cold = len(yaml_loads)
    first = _projection(project)
    capsys.readouterr()
    assert verdict_record.replay(["install"]) is True
    assert "up to date in " in capsys.readouterr().out
    yaml_loads.clear()

    _record()

    assert len(yaml_loads) == cold - 1
    assert _projection(project) == first
    capsys.readouterr()
    assert verdict_record.replay(["install"]) is True
    assert "up to date in " in capsys.readouterr().out


def _case_sensitive(path: Path) -> bool:
    probe = path / "CaseProbe"
    probe.mkdir()
    try:
        return not (path / "caseprobe").exists()
    finally:
        probe.rmdir()


def test_a_projected_hit_hashes_the_source_cased_copy(project: Path, capsys) -> None:
    """#6360 x #6359 (red before the fold: the projection dropped
    materialization_repo_url, so the hit looked for apm_modules/o/p and missed):
    the projected replay hashes the copy at apm_modules/O/P, where the install placed it."""
    modules = project / "apm_modules"
    if not _case_sensitive(modules):
        pytest.skip("needs a case-sensitive filesystem")
    placed = modules / "O" / "P"
    placed.parent.mkdir()
    (modules / "o" / "p").rename(placed)
    (modules / "o").rmdir()
    lock = project / "apm.lock.yaml"
    with lock.open("a", encoding="utf-8") as handle:
        handle.write("  materialization_repo_url: O/P\n")
    from apm_cli.deps.lockfile import LockFile

    row = LockFile.read(lock).dependencies["o/p"]
    assert row.to_dependency_ref().get_install_path(modules) == placed
    _record()
    capsys.readouterr()
    assert _projection(project), "the hit must read the projection"

    assert verdict_record.replay(["install"]) is True, "the source-cased copy was not found"
    assert "up to date in " in capsys.readouterr().out
    (placed / "apm.yml").write_text("name: tampered\n", encoding="utf-8")
    assert verdict_record.replay(["install"]) is False, "the hit did not hash apm_modules/O/P"
    assert capsys.readouterr().out == ""


def _version_one(project: Path) -> None:
    """A correctly keyed projection as #6359 (version 1) wrote it: no alias and no
    materialization_repo_url in its rows."""
    key = verdict_record._key(create=False)
    lock_text = (project / "apm.lock.yaml").read_bytes()
    tag = hmac.new(key, lock_text, hashlib.sha256).hexdigest()[:16]
    lock = lock_projection.project(yaml.safe_load(lock_text))
    dropped = ("alias", "materialization_repo_url")
    lock["dependencies"] = [
        {k: v for k, v in row.items() if k not in dropped} for row in lock["dependencies"]
    ]
    body = {"v": 1, "lock_tag": tag, "lock": lock}
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True)
    _set_projection(project, lock_projection._mac(key, payload.encode()) + "\n" + payload)


def test_a_version_one_projection_is_a_miss_and_the_full_run_re_records(
    project: Path, capsys
) -> None:
    """#6360 review (red at VERSION 1): a projection #6359 wrote decodes, the hit looks
    for apm_modules/o/p, and the recorder reuses that verified projection, so the
    record keeps omitting the source-cased path. #6824 (QL): another version is a
    strict miss, never a YAML fallback; the full run re-records at VERSION."""
    modules = project / "apm_modules"
    if not _case_sensitive(modules):
        pytest.skip("needs a case-sensitive filesystem")
    (modules / "o" / "p").rename(modules / "P")
    (modules / "o").rename(modules / "O")
    (modules / "P").rename(modules / "O" / "P")
    with (project / "apm.lock.yaml").open("a", encoding="utf-8") as handle:
        handle.write("  materialization_repo_url: O/P\n")
    _record()
    _version_one(project)
    capsys.readouterr()

    assert verdict_record.replay(["install"]) is False, "a version-1 projection hit"
    assert capsys.readouterr().out == ""
    _record()
    stored = _projection(project).partition("\n")[2]
    assert f'"v":{lock_projection.VERSION}' in stored, "re-recorded version 1"
    assert '"materialization_repo_url":"O/P"' in stored
    assert verdict_record.replay(["install"]) is True
    assert "up to date in " in capsys.readouterr().out
    (modules / "O" / "P" / "apm.yml").write_text("name: tampered\n", encoding="utf-8")
    assert verdict_record.replay(["install"]) is False, "the hit did not hash apm_modules/O/P"
    assert capsys.readouterr().out == ""


def _version_two(project: Path) -> None:
    """A correctly keyed projection as #6360 (version 2) wrote it: no native fields."""
    key = verdict_record._key(create=False)
    lock_text = (project / "apm.lock.yaml").read_bytes()
    tag = hmac.new(key, lock_text, hashlib.sha256).hexdigest()[:16]
    lock = lock_projection.project(yaml.safe_load(lock_text))
    dropped = ("native_plugin", "native_declared")
    lock["dependencies"] = [
        {k: v for k, v in row.items() if k not in dropped} for row in lock["dependencies"]
    ]
    body = {"v": 2, "lock_tag": tag, "lock": lock}
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True)
    _set_projection(project, lock_projection._mac(key, payload.encode()) + "\n" + payload)


def test_a_version_two_projection_is_a_miss_then_a_v3_record_hits(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """#6824 (QL): VERSION 3 carries the native fields the hit keys. A correctly
    keyed version-2 projection is a strict miss (never decoded, never a YAML
    fallback); the full run records version 3, and the next install hits."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _cells._claude_registered(project)
    _record()
    _version_two(project)
    capsys.readouterr()

    assert verdict_record.replay(["install"]) is False, "a version-2 projection hit"
    assert capsys.readouterr().out == ""
    _record()
    stored = _projection(project).partition("\n")[2]
    assert f'"v":{lock_projection.VERSION}' in stored, "the full run kept version 2"
    assert '"native_plugin":' in stored
    assert verdict_record.replay(["install"]) is True
    assert "up to date in " in capsys.readouterr().out
