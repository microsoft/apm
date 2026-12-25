"""``apm deps clean`` refuses a Windows junction at ``apm_modules`` like a symlink (#7889).

``Path.is_symlink()`` is False for a junction, so clean called rmtree on it and failed
with "Cannot call rmtree on a symbolic link", printing no remedy. ``os.lstat`` reports
junction metadata for ``apm_modules`` (a name-surrogate reparse point, as Windows does)
with ``os.path.isjunction`` absent, as on Python 3.11, so the cell runs on every OS.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.commands.deps.cli import clean
from apm_cli.constants import APM_MODULES_DIR

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]

_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
_MOUNT_POINT = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT: a junction, a name surrogate


class _JunctionStat:
    """The ``lstat`` of a directory junction: the folder's own result, plus the reparse
    attribute and tag Windows reports for it."""

    st_file_attributes = _REPARSE_POINT
    st_reparse_tag = _MOUNT_POINT

    def __init__(self, real: os.stat_result) -> None:
        self._real = real

    def __getattr__(self, name: str):
        return getattr(self._real, name)


def _modules(root: Path) -> Path:
    modules = root / APM_MODULES_DIR
    (modules / "acme" / "pkg").mkdir(parents=True)
    (modules / "keep.bin").write_bytes(b"keep\x00\xff")
    return modules


def test_a_junction_is_refused_with_the_remedy_and_left_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on 59146e0f (is_link asked os.path.isjunction, absent before 3.12): the
    junction is not refused, so clean removes the folder and prints no remedy."""
    modules = _modules(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        return _JunctionStat(info) if Path(os.fspath(path)).absolute() == modules else info

    monkeypatch.setattr(os, "lstat", lstat)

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
