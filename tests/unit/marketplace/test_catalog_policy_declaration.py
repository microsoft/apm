"""The catalog gate judges the policy of the root a command declared (#7010 fold c).

A lifecycle script that runs mid-command drops every invocation memo
(``forget_invocation_memos``), so the gate discovers policy again. It must
never forget whose policy it judges: the declared scope root and
``--no-policy`` outlive the memo clear and end with the command's scope.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
from apm_cli.marketplace import catalog_policy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-policy-violation-subjects")]


@pytest.fixture
def discovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, bool]]:
    seen: list[tuple[Path, bool]] = []

    def discover(root: Path, *, no_policy: bool):
        seen.append((root, no_policy))
        return None, None

    monkeypatch.setattr(catalog_policy, "_discover", discover)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return seen


def test_a_script_mid_command_keeps_the_declared_root(
    tmp_path: Path, discovered: list[tuple[Path, bool]]
) -> None:
    declared = tmp_path / "declared"
    declared.mkdir()

    with invocation_scope():
        catalog_policy.declare_catalog_policy(declared, no_policy=True)
        catalog_policy._blocking_policy()
        forget_invocation_memos()  # what a lifecycle command script triggers
        catalog_policy._blocking_policy()

    assert discovered == [(declared.resolve(), True), (declared.resolve(), True)]


def test_the_declaration_ends_with_the_command(
    tmp_path: Path, discovered: list[tuple[Path, bool]]
) -> None:
    """Negative control: the next command that declares nothing judges its cwd."""
    declared = tmp_path / "declared"
    declared.mkdir()
    with invocation_scope():
        catalog_policy.declare_catalog_policy(declared, no_policy=True)

    with invocation_scope():
        catalog_policy._blocking_policy()

    assert discovered == [((tmp_path / "cwd").resolve(), False)]
