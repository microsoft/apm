"""Projection roots: only an in-project link target becomes a root (#5507 boundary).

PROMISE: P-INV-I5 -- unmanaged_files never governs a path outside the project
or the whole project through a linked governed entry (source: #5507 record
https://github.com/microsoft/apm/issues/5507#issuecomment-7679526716).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.policy import unmanaged_scan

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def test_a_link_resolving_outside_or_to_the_project_root_adds_no_projection_root(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    try:
        (project / ".claude" / "out").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
        (project / ".claude" / "root").symlink_to(project, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")

    assert unmanaged_scan._projection_roots(project, ".claude/out") == {".claude/out"}
    assert unmanaged_scan._projection_roots(project, ".claude/root") == {".claude/root"}
