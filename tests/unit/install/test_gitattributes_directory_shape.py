"""#6489: a claim recorded with a trailing '/' is a directory, never a file claim.

A directory-shaped claim that is missing or cannot be inspected never prunes
its ancestor claim, so the ancestor's marking and its diagnostics survive.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.helpers.gitattributes import (
    deployed_paths,
    marking_drift,
    sync_generated_marking,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_LOCK = """lockfile_version: '4'
dependencies:
- repo_url: _local/alpha
  name: alpha
  version: 0.1.0
  source: local
  local_path: ../alpha
  deployed_files:
  - .claude/skills/a
  - .claude/skills/a/refs/
deployments:
- kind: project-relative
  target: claude
  value: .claude/skills/a
  scope: project
  owners: [../alpha]
  active_owner: ../alpha
  content_hash: null
- kind: project-relative
  target: claude
  value: .claude/skills/a/refs/
  scope: project
  owners: [../alpha]
  active_owner: ../alpha
  content_hash: null
"""


def _files(root: Path, *rels: str) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("f", encoding="utf-8")


def test_a_missing_directory_claim_never_prunes_its_ancestor(tmp_path: Path) -> None:
    _files(tmp_path, ".claude/skills/a/SKILL.md")
    dependency = SimpleNamespace(
        deployed_files=[".claude/skills/a", ".claude/skills/a/refs/"], deployed_file_hashes={}
    )
    lock = SimpleNamespace(
        local_deployed_files=[],
        local_deployed_file_hashes={},
        dependencies={"acme/kit": dependency},
    )

    assert deployed_paths(lock, tmp_path) == [".claude/skills/a/SKILL.md"]


def test_an_uninspectable_directory_claim_keeps_the_marking_and_audit_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()  # the repository root, found by its .git entry
    _files(tmp_path, ".claude/skills/a/SKILL.md", ".claude/skills/a/refs/r.md")
    (tmp_path / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    sync_generated_marking(tmp_path)
    block = (tmp_path / ".gitattributes").read_bytes()
    assert b"/.claude/skills/a/SKILL.md linguist-generated" in block
    assert b"/.claude/skills/a/refs/r.md linguist-generated" in block

    refs = os.path.join(os.fspath(tmp_path.resolve()), ".claude", "skills", "a", "refs")
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == refs:
            raise PermissionError(13, "Permission denied", refs)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    sync_generated_marking(tmp_path)

    assert (tmp_path / ".gitattributes").read_bytes() == block
    drift = marking_drift(tmp_path)
    assert drift is not None
    assert drift.startswith(".gitattributes not fully evaluated: "), drift
