"""The build identity is computed once per process (#5838 floor review).

A source or editable install hashes every file of the APM package to key its
verdict records and build stamps. Each call used to walk the whole tree again,
so a 23-plugin re-pass hashed ~600 MB; the owner now memoizes it under a lock.
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from apm_cli.install import verdict_record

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
    yield package
    verdict_record.reset_build_identity()


def test_the_source_tree_is_hashed_once_across_concurrent_calls(
    fake_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    read = verdict_record._read_nofollow

    def counted(path: str):
        if path.endswith("__init__.py"):
            reads.append(path)
        return read(path)

    monkeypatch.setattr(verdict_record, "_read_nofollow", counted)
    with ThreadPoolExecutor(max_workers=8) as pool:
        identities = set(pool.map(lambda _: verdict_record._build_identity(), range(32)))
    identities.add(verdict_record._build_identity())
    assert len(reads) == 1
    assert len(identities) == 1


def test_the_memoized_identity_is_the_tree_identity(fake_tree: Path) -> None:
    first = verdict_record._build_identity()
    assert first.startswith(b"source|") and first == verdict_record._build_identity()
    (fake_tree / "core.py").write_text("x = 2\n", encoding="utf-8")
    assert verdict_record._build_identity() == first  # one process, one identity
    verdict_record.reset_build_identity()
    assert verdict_record._build_identity() != first  # the next process sees the edit
