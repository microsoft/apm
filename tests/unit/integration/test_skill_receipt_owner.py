"""A rowless skill member is adopted only on the installing package's receipt (#7990)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.integration.skill_adoption import skill_tree_baselines
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


@pytest.mark.parametrize(
    ("installing", "adopted"),
    [("org/pa", True), ("org/pb", False)],
    ids=["own-receipt", "another-packages-receipt"],
)
def test_a_rowless_member_is_adopted_only_on_the_installing_packages_receipt(
    tmp_path: Path, installing: str, adopted: bool
) -> None:
    """Every file of the deployed folder still holds bytes this installation
    receipted for org/pa, and no lock row claims it. Installing org/pa adopts the
    member; installing org/pb, which ships the same skill, adopts nothing. Either way
    the decision only reads: the deployed file keeps its bytes."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: s\n---\nBody.\n", encoding="ascii")
    destination = tmp_path / "deployed/s"
    destination.mkdir(parents=True)
    skill = destination / "SKILL.md"
    skill.write_bytes((source / "SKILL.md").read_bytes())
    digest = compute_file_hash(skill)
    record = SimpleNamespace(content_hash=digest, owners=("org/pa",))
    integrator = SkillIntegrator()
    integrator._materialization_session = SimpleNamespace(
        baseline=lambda path, _targets: digest if path == skill else None,
        receipt_held=lambda _path: True,
        _physical_keys={skill.resolve().as_posix(): "k"},
        _records={"k": record},
        locked_sources=None,
    )

    baselines = skill_tree_baselines(
        integrator,
        source,
        destination,
        ignore=lambda _directory, _names: [],
        owned=lambda _path: False,
        force=False,
        owner=installing,
        targets=[KNOWN_TARGETS["copilot"]],
    )

    assert baselines == ({skill: digest} if adopted else {})
    assert skill.read_bytes() == (source / "SKILL.md").read_bytes()
