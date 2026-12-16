"""#6415: the decide seam reads this run's frozen disposition, never an earlier run's.

One interpreter can run several installs (tests, embedders): a frozen run before a
normal one must not make the normal decide call a stale block a no-op.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.helpers.gitattributes import decided_noop, note_frozen_run

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_CLAIM = ".claude/rules/alpha.md"
_LOCK = f"""lockfile_version: '4'
dependencies:
- repo_url: _local/alpha
  name: alpha
  version: 0.1.0
  source: local
  local_path: ../alpha
  deployed_files:
  - {_CLAIM}
deployments:
- kind: project-relative
  target: claude
  value: {_CLAIM}
  scope: project
  owners: [../alpha]
  active_owner: ../alpha
  content_hash: null
"""
# The block marks nothing although the lock records a deployed file: stale.
_STALE = "# BEGIN apm generated files: /\n# END apm generated files: /\n"


def test_a_frozen_run_does_not_make_a_later_decide_a_no_op(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()  # the repository root, found by its .git entry
    (tmp_path / _CLAIM).parent.mkdir(parents=True)
    (tmp_path / _CLAIM).write_text("deployed\n", encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    (tmp_path / ".gitattributes").write_text(_STALE, encoding="utf-8")

    note_frozen_run(True)
    frozen = decided_noop(tmp_path, "no-op")
    note_frozen_run(False)
    normal = decided_noop(tmp_path, "no-op")

    assert frozen == "no-op"
    assert normal == "a change (the .gitattributes block would change)"
    assert (tmp_path / ".gitattributes").read_text(encoding="utf-8") == _STALE
