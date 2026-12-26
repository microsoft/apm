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
        _aliases={},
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


@pytest.mark.parametrize("admitted", [True, False], ids=["rename-admitted", "rename-not-admitted"])
def test_a_renamed_package_recovers_its_own_rowless_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, admitted: bool
) -> None:
    """A receipt written for ``pkg``, whose lock claim now names ``new`` (a package
    identity rename). Once the install admits the proven rename, the session trusts
    the receipt as ``new``'s, so ``new`` recovers its own rowless member, as
    ``session.baseline`` does; without the admission nothing is trusted."""
    from apm_cli.core.deployment_ledger import (
        DeploymentLedgerCodec,
        DeploymentMaterializationSession,
    )
    from apm_cli.core.deployment_state import DeploymentLedger, DeploymentRecord
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.integration.skill_adoption import own_receipt_baseline

    target = KNOWN_TARGETS["claude"]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    root = tmp_path / "consumer"
    path = target.skills_deploy_path(root) / "s/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered\n", encoding="utf-8")
    digest = compute_file_hash(path)
    locator = DeploymentLedgerCodec.locator_for_path(
        path, project_root=root, target=target, scope=InstallScope.PROJECT
    )

    def lock(owner: str) -> LockFile:
        locked = LockFile()
        locked.dependencies[owner] = LockedDependency(repo_url=owner)
        record = DeploymentRecord(locator, (owner,), owner, digest)
        DeploymentLedgerCodec.apply_to_lockfile(
            DeploymentLedger({locator.key: record}), locked, write_legacy_views=False
        )
        return locked

    writer = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock("pkg"))
    writer.record({path: digest}, [target], "pkg")
    writer.flush()
    session = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock("new"))
    if admitted:
        session.admit_proven_renames({"pkg": "new"})

    recovered = own_receipt_baseline(session, "new")(path, [target])

    assert recovered == (digest if admitted else None)
    assert own_receipt_baseline(session, "pkg")(path, [target]) is None
    assert path.read_text(encoding="utf-8") == "rendered\n"
