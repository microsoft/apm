"""Write backstop of the lockfile format gate (#5549 security fold 3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile, LockfileFormatError
from apm_cli.deps.lockfile_generator import LockfileGeneratorError

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-lockfile-generator-compatibility"),
]

_UNKNOWN_KIND = """lockfile_version: '4'
apm_version: 0.25.0
dependencies: []
deployments:
- kind: future-kind
  target: copilot
  value: .github/instructions/a.instructions.md
  runtime: null
  scope: project
  owners:
  - ../pkg
  active_owner: ../pkg
  content_hash: sha256:00
"""


def test_write_backstop_refuses_an_unknown_deployment_kind_without_a_prior_read(tmp_path: Path):
    """Fold 3: a caller that never read the file still cannot overwrite what it cannot read."""
    path = tmp_path / "apm.lock.yaml"
    path.write_text(_UNKNOWN_KIND, encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises((LockfileGeneratorError, LockfileFormatError)) as exc:
        LockFile(mcp_servers=["new"]).write(path)
    assert "aside" not in str(exc.value).lower()
    assert path.read_bytes() == before
