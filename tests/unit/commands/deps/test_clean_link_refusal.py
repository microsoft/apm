"""``apm deps clean`` refuses a Windows junction at ``apm_modules`` like a symlink (#7889).

``Path.is_symlink()`` is False for a junction, so clean called rmtree on it and failed
with "Cannot call rmtree on a symbolic link", printing no remedy. Junction detection is
patched at the ``os.path`` boundary, so the cell runs on every OS.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.commands.deps.cli import clean
from apm_cli.constants import APM_MODULES_DIR

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


def _modules(root: Path) -> Path:
    modules = root / APM_MODULES_DIR
    (modules / "acme" / "pkg").mkdir(parents=True)
    (modules / "keep.bin").write_bytes(b"keep\x00\xff")
    return modules


def test_a_junction_is_refused_with_the_remedy_and_left_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on cb897d63: the junction is not refused, so clean removes the folder (on
    Windows, rmtree fails on the junction) and prints no remedy."""
    modules = _modules(tmp_path)
    monkeypatch.chdir(tmp_path)
    real = getattr(os.path, "isjunction", lambda _path: False)
    monkeypatch.setattr(
        os.path,
        "isjunction",
        lambda path: Path(path).absolute() == modules or real(path),
        raising=False,
    )

    result = CliRunner().invoke(clean, ["--yes"])

    assert result.exit_code == 1, result.output
    assert result.stderr.startswith("[x] apm_modules is a link"), result.output
    # The remedy rides with the refusal on stderr once #7899 lands; stdout before it.
    hints = [line for line in result.output.splitlines() if "to remove only the link." in line]
    assert len(hints) == 1 and hints[0].startswith("[i] Run '"), result.output
    assert (modules / "keep.bin").read_bytes() == b"keep\x00\xff"


def test_a_real_folder_is_still_cleaned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: no link, so clean removes apm_modules as before."""
    modules = _modules(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(clean, ["--yes"])

    assert result.exit_code == 0, result.output
    assert not modules.exists()
