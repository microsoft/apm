"""#5822: one owner drops group and other bits after a resolved-value config write."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from apm_cli.adapters.client import config_journal

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits"),
]


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    class _Logger:
        def warning(self, message: str) -> None:
            seen.append(message)

    monkeypatch.setattr("apm_cli.core.command_logger.library_logger", lambda: _Logger())
    return seen


def _config(tmp_path: Path, mode: int) -> Path:
    path = tmp_path / "config.toml"
    path.write_text("x = 1\n", encoding="utf-8")
    path.chmod(mode)
    return path


def test_a_shared_file_loses_group_and_other_bits_with_one_warning(
    tmp_path: Path, warnings: list[str]
) -> None:
    path = _config(tmp_path, 0o664)
    config_journal.restrict_config_after_resolved_write(path)
    config_journal.restrict_config_after_resolved_write(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(warnings) == 1 and "664 -> 600" in warnings[0] and str(path) in warnings[0]


def test_an_owner_only_file_is_unchanged_and_silent(tmp_path: Path, warnings: list[str]) -> None:
    path = _config(tmp_path, 0o600)
    config_journal.restrict_config_after_resolved_write(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert warnings == []


def test_a_symlink_and_its_target_are_untouched(tmp_path: Path, warnings: list[str]) -> None:
    target = _config(tmp_path, 0o644)
    link = tmp_path / "linked.toml"
    link.symlink_to(target)
    config_journal.restrict_config_after_resolved_write(link)
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert warnings == []


def test_another_users_file_is_named_not_changed(
    tmp_path: Path, warnings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config(tmp_path, 0o644)
    real_fstat = os.fstat

    def foreign(fd: int) -> os.stat_result:
        info = list(real_fstat(fd))
        info[stat.ST_UID] = os.geteuid() + 1
        return os.stat_result(info)

    monkeypatch.setattr(os, "fstat", foreign)
    config_journal.restrict_config_after_resolved_write(path)
    monkeypatch.undo()
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert len(warnings) == 1 and "not your file" in warnings[0]


def test_only_a_noted_resolved_value_counts() -> None:
    class _Adapter:
        pass

    adapter = _Adapter()
    config_journal.note_resolved_value(adapter, "")
    assert not config_journal.stores_resolved_value(adapter)
    config_journal.note_resolved_value(adapter, "resolved-pat")
    assert config_journal.stores_resolved_value(adapter)


def test_registry_declared_values_cover_value_and_default() -> None:
    server_info = {
        "packages": [
            {
                "runtime_arguments": [
                    {"variables": {"A": {"value": "x"}, "B": {"default": "y"}, "C": {}}}
                ],
                "package_arguments": [{"variables": {"A": {"default": "z"}}}],
            }
        ]
    }
    assert config_journal.registry_declared_values(server_info) == {"A": {"x", "z"}, "B": {"y"}}
