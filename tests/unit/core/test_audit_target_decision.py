"""Audit intent uses current declarations without reinterpreting install defaults."""

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.target_detection import (
    EffectiveTargetDecision,
    resolve_audit_target_decision,
    resolve_deployment_target_decision,
)
from apm_cli.deps.lockfile import LockFile

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("manifest", "recorded", "expected", "source"),
    [
        (["copilot"], ("grok-cloud",), ("copilot",), "apm.yml"),
        (None, ("grok-cloud",), ("grok-cloud",), "deployment ledger"),
        (None, ("claude", "copilot"), ("claude", "copilot"), "deployment ledger"),
        (None, (), None, "auto-detect"),
    ],
)
def test_audit_target_intent(
    manifest: list[str] | None,
    recorded: tuple[str, ...],
    expected: tuple[str, ...] | None,
    source: str,
) -> None:
    decision = resolve_audit_target_decision(manifest_target=manifest, recorded_targets=recorded)
    assert decision.canonical_targets == expected
    assert decision.source == source


@pytest.mark.parametrize(
    ("manifest", "recorded", "expected", "fallback_calls"),
    [
        (["claude"], ("copilot",), ("claude",), 0),
        (None, ("copilot",), ("copilot",), 0),
        (None, (), ("opencode",), 1),
    ],
)
def test_deployment_fallback_runs_only_without_declared_or_recorded_targets(
    manifest: list[str] | None,
    recorded: tuple[str, ...],
    expected: tuple[str, ...],
    fallback_calls: int,
) -> None:
    """A saved default or autodetection never retargets a recorded deployment (#4059)."""
    calls: list[None] = []

    def fallback() -> EffectiveTargetDecision:
        calls.append(None)
        return EffectiveTargetDecision(["opencode"], "apm config target")

    decision = resolve_deployment_target_decision(
        manifest_target=manifest, recorded_targets=recorded, fallback=fallback
    )
    assert decision.canonical_targets == expected
    assert len(calls) == fallback_calls


@pytest.mark.parametrize(
    ("records", "scope", "expected"),
    [
        (None, "project", ()),
        ([], "project", ()),
        ([("grok-cloud", "user")], "project", ()),
        ([("unknown", "project")], "project", ()),
        ([("grok-cloud", "user")], "user", ("grok-cloud",)),
        (
            [("grok-cloud", "project"), ("copilot", "project"), ("grok-cloud", "project")],
            "project",
            ("copilot", "grok-cloud"),
        ),
    ],
)
def test_recorded_target_names(
    records: list[tuple[str, str]] | None, scope: str, expected: tuple[str, ...]
) -> None:
    lock = LockFile(_deployments_present=True)
    if records is not None:
        ledger_records = {}
        for index, (target, record_scope) in enumerate(records):
            locator = DeploymentLocator(
                kind=LocatorKind.PROJECT_RELATIVE,
                target=target,
                value=f".grok/skills/example-{index}/SKILL.md",
                runtime=None,
                scope=record_scope,
            )
            ledger_records[locator.key] = DeploymentRecord(
                locator=locator, owners=("example",), active_owner="example", content_hash=None
            )
        lock.deployment_ledger = DeploymentLedger(records=ledger_records)
    assert (
        DeploymentLedgerCodec.recorded_target_names(
            lock, scope=scope, supported_targets=("copilot", "grok-cloud")
        )
        == expected
    )


def test_synthesized_legacy_targets_are_not_recorded_intent() -> None:
    lock = LockFile.from_yaml(
        "lockfile_version: '1'\n"
        "local_deployed_files:\n"
        "  - .claude/skills/example/SKILL.md\n"
        "  - .agents/skills/example/SKILL.md\n"
    )
    assert not lock._deployments_present
    assert {row.locator.target for row in lock.deployment_ledger.records.values()} == {
        "claude",
        "legacy",
    }
    assert (
        DeploymentLedgerCodec.recorded_target_names(
            lock, scope="project", supported_targets=("claude", "copilot")
        )
        == ()
    )


@pytest.mark.parametrize(
    ("root", "user_scope", "expected"),
    [(".apm", True, ["antigravity"]), ("proj", False, ["copilot"])],
)
def test_audit_targets_follow_the_recorded_user_rows(
    tmp_path, monkeypatch, root: str, user_scope: bool, expected: list[str]
) -> None:
    """#7709: a user lock names its targets; the project scope is unchanged."""
    from apm_cli.integration.targets import resolve_audit_targets

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    project = tmp_path / root
    project.mkdir()
    (project / "apm.yml").write_text("name: r\nversion: 0.0.0\n", encoding="utf-8")
    value = ".gemini/config/skills/alpha/SKILL.md"
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\nmanifest_targets: []\ndependencies:\n"
        f"- repo_url: acme/skills\n  deployed_files:\n  - {value}\n"
        "deployments:\n- kind: project-relative\n  target: antigravity\n"
        f"  value: {value}\n  scope: user\n  owners:\n  - acme/skills\n"
        "  active_owner: acme/skills\n",
        encoding="utf-8",
    )
    targets = resolve_audit_targets(project, user_scope=user_scope)
    assert [profile.name for profile in targets] == expected
