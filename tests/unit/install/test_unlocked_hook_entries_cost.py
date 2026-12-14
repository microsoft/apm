"""#6260 cost: the unlocked-hook gate's fs work on a project with no hook sidecar.

Every project-scope no-op install asks the gate, so a project where APM never
merged a hook entry must pay only one ``stat`` of each active merged hook
target's ``apm-hooks.json`` and read nothing; once per command. Counted at the
``os``/``io`` boundary, never by patching the owner.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.deps.lockfile import LockFile
from apm_cli.install import unlocked_hook_entries

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]


@pytest.fixture
def fs_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for name in ("stat", "lstat", "scandir", "listdir"):
        real = getattr(os, name)

        def spy(path=".", *args, _real=real, _name=name, **kwargs):
            calls.append((_name, os.fspath(path)))
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, spy)
    real_open = io.open

    def open_spy(file, *args, **kwargs):
        calls.append(("open", os.fspath(file)))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", open_spy)
    return calls


def _project(tmp_path: Path) -> Path:
    for rel in (".claude/settings.json", ".cursor/hooks.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text('{"hooks": {}}', encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    return tmp_path


def test_without_a_sidecar_the_gate_stats_each_active_sidecar_once_and_reads_nothing(
    tmp_path: Path, fs_calls: list[tuple[str, str]]
) -> None:
    root = _project(tmp_path)
    fs_calls.clear()

    with invocation_scope():
        first = unlocked_hook_entries.pending(root, LockFile(), ["claude", "cursor", "copilot"])
        again = unlocked_hook_entries.pending(root, LockFile(), ["claude", "cursor", "copilot"])

    assert first is False and again is False
    assert sorted(fs_calls) == [
        ("stat", str(root / ".claude" / "apm-hooks.json")),
        ("stat", str(root / ".cursor" / "apm-hooks.json")),
    ]


def test_a_project_without_a_merged_hook_target_costs_nothing(
    tmp_path: Path, fs_calls: list[tuple[str, str]]
) -> None:
    root = _project(tmp_path)
    fs_calls.clear()

    assert unlocked_hook_entries.pending(root, LockFile(), ["copilot"]) is False
    assert fs_calls == []
