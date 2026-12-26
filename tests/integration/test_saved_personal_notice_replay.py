"""Component tests for saved personal harness replay announcements (#7072)."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.command_logger import CommandLogger
from apm_cli.install import fast_output
from apm_cli.install.harness_overlay import save_choice
from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.models.apm_package import APMPackage

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)


def test_fast_output_announce_targets_emits_saved_notice_and_clears_on_remove(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    for var in CI_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    _git_init(tmp_path)
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    manifest = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    save_choice(tmp_path, ("cursor",))

    resolved = SimpleNamespace(targets=("opencode",), source="--target flag")
    logger = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger, resolved)

    out = capsys.readouterr().out
    expected_notice = (
        "Re-applied saved personal harness(es): cursor. "
        "To stop re-applying, run: apm targets remove cursor --local"
    )
    assert "Targets: opencode, cursor" in out
    assert out.count(expected_notice) == 1

    # Removing the saved local harness clears the notice on subsequent installs.
    save_choice(tmp_path, ())
    logger2 = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger2, resolved)

    after_out = capsys.readouterr().out
    assert "Targets: opencode" in after_out
    assert "Re-applied saved personal" not in after_out


def test_fast_output_announce_targets_resolves_default_targets_when_none(
    tmp_path: Path, capsys
) -> None:
    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ntargets:\n  - opencode\n", encoding="utf-8"
    )
    manifest = APMPackage.from_apm_yml(tmp_path / "apm.yml")

    logger = CommandLogger("install")
    fast_output._announce_targets(tmp_path, manifest, logger, None)

    out = capsys.readouterr().out
    assert "Targets: opencode" in out
