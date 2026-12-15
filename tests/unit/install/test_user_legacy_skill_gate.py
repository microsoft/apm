"""The user-scope reach of legacy skill retirement (#6254): the canonical copy first.

A legacy ``~/.config/opencode/skills/<skill>`` folder may go only after its
canonical ``~/.agents/skills`` copy is written and byte-identical, so a run that
stops between the two steps leaves both copies.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.skill_path_migration import MigrationPlan, gate_user_legacy_plans
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_LEGACY = ".config/opencode/skills/demo/SKILL.md"
_CANONICAL = ".agents/skills/demo/SKILL.md"
_PLAN = MigrationPlan(src_path=_LEGACY, dst_path=_CANONICAL, dep_name="demo")


@pytest.mark.parametrize(
    ("canonical", "written", "goes"),
    [
        ("# demo\n", True, True),
        (None, True, False),
        ("# edited\n", True, False),
        (None, False, True),
    ],
    ids=["verified", "canonical-not-written", "canonical-differs", "dry-run-render"],
)
def test_a_legacy_copy_goes_only_after_its_canonical_copy_is_verified(
    tmp_path: Path, canonical: str | None, written: bool, goes: bool
) -> None:
    legacy = tmp_path / _LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# demo\n", encoding="utf-8")
    if canonical is not None:
        (tmp_path / _CANONICAL).parent.mkdir(parents=True)
        (tmp_path / _CANONICAL).write_text(canonical, encoding="utf-8")
    rendered = {_CANONICAL: compute_file_hash(legacy)}

    allowed, kept = gate_user_legacy_plans([_PLAN], tmp_path, rendered, written=written)

    assert allowed == ([_PLAN] if goes else [])
    assert (kept == {}) is goes
    if not goes:
        assert kept[".config/opencode/skills/demo"].startswith("it is not byte-identical")


def test_the_migration_removes_nothing_when_the_new_copy_is_missing(tmp_path: Path, capsys) -> None:
    """Checked immediately before removal, whatever the plan said (QL PX24 C1)."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.skill_path_migration import execute_migration
    from tests.utils.deployment_evidence import receipted_evidence

    legacy = tmp_path / _LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# demo\n", encoding="utf-8")

    result = execute_migration(
        [_PLAN],
        LockFile(),
        tmp_path,
        evidence=receipted_evidence(tmp_path),
        verify_canonical=True,
    )

    assert legacy.read_text(encoding="utf-8") == "# demo\n"
    assert result.deleted == [] and result.kept == [_LEGACY]
    said = " ".join(capsys.readouterr().out.split())
    assert f"Kept {legacy}: it is not byte-identical" in said, said
