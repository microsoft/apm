"""The build identity is computed once per process (#5838 floor review).

A source or editable install hashes every file of the APM package to key its
verdict records and build stamps. Each call used to walk the whole tree again,
so a 23-plugin re-pass hashed ~600 MB; the owner now memoizes it under a lock.
"""

from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from apm_cli.install import local_plugin_image, verdict_record

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


@pytest.fixture
def fake_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import apm_cli

    package = tmp_path / "site" / "apm_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VERSION = 1\n", encoding="utf-8")
    (package / "core.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(apm_cli, "__file__", str(package / "__init__.py"))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    verdict_record.reset_build_identity()
    local_plugin_image.reset_build_stamp()
    yield package
    verdict_record.reset_build_identity()
    local_plugin_image.reset_build_stamp()


def _counting(monkeypatch: pytest.MonkeyPatch, name: str, target: Path) -> list[str]:
    """Count calls of ``os.<name>`` on *target* (the I/O boundary), widening races."""
    calls: list[str] = []
    real = getattr(os, name)

    def counted(path, *args, **kwargs):
        if os.fspath(path) == str(target):
            calls.append(os.fspath(path))
            time.sleep(0.05)  # widen the race a bare cache would lose
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, name, counted)
    return calls


def test_the_source_tree_is_hashed_once_across_concurrent_calls(
    fake_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opens = _counting(monkeypatch, "open", fake_tree / "__init__.py")
    with ThreadPoolExecutor(max_workers=8) as pool:
        identities = set(pool.map(lambda _: verdict_record._build_identity(), range(32)))
    identities.add(verdict_record._build_identity())
    assert len(opens) == 1
    assert len(identities) == 1


def test_the_memoized_identity_is_the_tree_identity(fake_tree: Path) -> None:
    first = verdict_record._build_identity()
    assert first.startswith(b"source|") and first == verdict_record._build_identity()
    (fake_tree / "core.py").write_text("x = 2\n", encoding="utf-8")
    assert verdict_record._build_identity() == first  # one process, one identity
    verdict_record.reset_build_identity()
    assert verdict_record._build_identity() != first  # the next process sees the edit


def test_the_build_stamp_is_fingerprinted_once_across_concurrent_calls(
    fake_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lstats = _counting(monkeypatch, "lstat", fake_tree / "core.py")
    with ThreadPoolExecutor(max_workers=8) as pool:
        stamps = set(pool.map(lambda _: local_plugin_image.build_stamp(), range(32)))
    assert len(lstats) == 1
    assert len(stamps) == 1


def test_a_source_tree_stamp_reads_no_file_content(
    fake_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stamp is a hint: a source tree costs one lstat per file, never ~12 MB of reads."""

    real_open = os.open

    def no_reads(path, *args, **kwargs):
        assert not os.fspath(path).startswith(str(fake_tree)), f"read {path}"
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", no_reads)
    identity = local_plugin_image.stamp_identity()
    assert identity.startswith(b"source-stat|")
    core = fake_tree / "core.py"
    core.write_text("x = 22\n", encoding="utf-8")
    os.utime(core, ns=(1, 1))
    assert local_plugin_image.stamp_identity() != identity
    assert local_plugin_image.build_stamp() == local_plugin_image.build_stamp()


def test_an_installed_build_stamps_with_the_verdict_identity(fake_tree: Path) -> None:
    dist = fake_tree.parent / "apm_cli-0.0.0.dist-info"
    dist.mkdir()
    (dist / "RECORD").write_text("apm_cli/__init__.py,sha256=x,12\n", encoding="utf-8")
    assert local_plugin_image.stamp_identity() == verdict_record._build_identity()
    assert local_plugin_image.stamp_identity().startswith(b"installed|")
