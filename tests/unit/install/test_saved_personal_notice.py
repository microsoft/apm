"""Unit tests for the re-applied saved personal harnesses notice (#7072)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.command_logger import CommandLogger
from apm_cli.core.target_detection import TargetSplit
from apm_cli.install import fast_output
from apm_cli.install.harness_overlay import (
    SOURCE_FLAG,
    SOURCE_HOME,
    SOURCE_SAVED,
    saved_personal_notice,
)
from apm_cli.models.apm_package import APMPackage

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def test_saved_personal_notice_lists_reapplied_harnesses_and_remedy() -> None:
    resolved = SimpleNamespace(targets=("opencode",), source="--target flag")
    ctx = SimpleNamespace(
        target_split=TargetSplit(
            mode="inferred",
            team=frozenset(),
            declared=frozenset(),
            outside=frozenset(),
            source="--target flag",
        ),
        personal_targets=("claude", "cursor"),
        personal_source=SOURCE_SAVED,
    )

    msg = saved_personal_notice(resolved, ctx)
    assert msg is not None
    assert "claude, cursor" in msg
    assert "apm targets remove claude --local; apm targets remove cursor --local" in msg


def test_saved_personal_notice_silent_when_not_saved_or_empty() -> None:
    resolved = SimpleNamespace(targets=("opencode",), source="--target flag")
    for source, targets in (
        (SOURCE_HOME, ("cursor",)),
        (SOURCE_FLAG, ("cursor",)),
        (SOURCE_SAVED, ()),
        (SOURCE_SAVED, ("opencode",)),
    ):
        ctx = SimpleNamespace(
            target_split=TargetSplit(
                mode="explicit",
                team=frozenset(("opencode",)),
                declared=frozenset(("opencode",)),
                outside=frozenset(),
                source="--target flag",
            ),
            personal_targets=targets,
            personal_source=source,
        )
        assert saved_personal_notice(resolved, ctx) is None


def test_command_logger_announces_saved_personal_only_once(monkeypatch) -> None:
    printed: list[str] = []
    monkeypatch.setattr(
        "apm_cli.core.command_logger._rich_info",
        lambda msg, symbol="info": printed.append(f"[{symbol}] {msg}"),
    )
    logger = CommandLogger("install")
    logger.announce_saved_personal("first")
    logger.announce_saved_personal("second")

    assert printed == ["[info] first"]


def test_fast_output_announce_targets_resolves_default_targets_when_none(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ntargets:\n  - opencode\n", encoding="utf-8"
    )
    manifest = APMPackage.from_apm_yml(tmp_path / "apm.yml")

    printed: list[str] = []
    monkeypatch.setattr(
        "apm_cli.core.command_logger._rich_info",
        lambda msg, symbol="info": printed.append(msg),
    )

    logger = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger, None)

    assert len(printed) == 1
    assert "Targets: opencode" in printed[0]
