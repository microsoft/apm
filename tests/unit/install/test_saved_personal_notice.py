"""Unit tests for the re-applied saved personal harnesses notice (#7072)."""

import subprocess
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
    save_choice,
    saved_personal_notice,
)
from apm_cli.models.apm_package import APMPackage

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)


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
    assert "apm targets remove <harness> --local" in msg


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


def test_fast_output_announce_targets_emits_saved_notice_and_clears_on_remove(
    tmp_path: Path, monkeypatch
) -> None:
    _git_init(tmp_path)
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    manifest = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    save_choice(tmp_path, ("cursor",))

    printed: list[str] = []
    monkeypatch.setattr(
        "apm_cli.core.command_logger._rich_info",
        lambda msg, symbol="info": printed.append(msg),
    )

    resolved = SimpleNamespace(targets=("opencode",), source="--target flag")
    logger = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger, resolved)

    assert len(printed) == 2
    assert "Targets: opencode, cursor" in printed[0]
    assert "cursor" in printed[1]
    assert "apm targets remove <harness> --local" in printed[1]

    # Removing the saved local harness clears the notice on subsequent installs.
    save_choice(tmp_path, ())
    printed.clear()
    logger2 = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger2, resolved)

    assert len(printed) == 1
    assert "Targets: opencode" in printed[0]
