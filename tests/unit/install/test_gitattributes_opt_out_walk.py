"""GA15 (#6489): an opted-out repository is never walked, warned about or written."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.helpers.gitattributes import OPT_OUT_LINE, sync_generated_marking

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_SKILL = ".claude/skills/optout"
_LOCK = f"""lockfile_version: '4'
dependencies:
- repo_url: _local/alpha
  name: alpha
  version: 0.1.0
  source: local
  local_path: ../alpha
  deployed_files:
  - {_SKILL}
"""


def test_an_opted_out_repository_never_walks_or_warns_about_a_directory_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()  # the repository root, found by its .git entry
    (tmp_path / _SKILL / "r").mkdir(parents=True)
    (tmp_path / _SKILL / "r" / "r.md").write_text("r", encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    attributes = tmp_path / ".gitattributes"
    attributes.write_text(f"*.md text\n{OPT_OUT_LINE}\n", encoding="utf-8")
    before, mtime = attributes.read_bytes(), attributes.stat().st_mtime_ns
    claimed = os.path.join(os.fspath(tmp_path.resolve()), *_SKILL.split("/"))
    walked: list[str] = []
    real_scandir = os.scandir

    def scandir(path=".", *args, **kwargs):
        if os.fspath(path).startswith(claimed):
            walked.append(os.fspath(path))
            # Unreadable: a walk would also print a misleading "Kept" warning.
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    from apm_cli.utils.console import EMITTED

    start = len(EMITTED)
    sync_generated_marking(tmp_path)

    assert walked == []
    assert EMITTED[start:] == []
    assert attributes.read_bytes() == before
    assert attributes.stat().st_mtime_ns == mtime
