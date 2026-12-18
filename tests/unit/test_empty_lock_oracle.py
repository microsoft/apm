"""The empty-lock oracle is at least as strong as the deletion pins it replaced (#3188)."""

from __future__ import annotations

import pytest

from tests.utils.empty_lock import is_empty_lock_text

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_KEPT = (
    "lockfile_version: '2'\n"
    "apm_version: 0.40.2\n"
    "manifest_targets:\n- claude\n"
    "dependencies: []\n"
    "deployments: []\n"
)


def test_the_lock_the_last_uninstall_writes_is_empty() -> None:
    assert is_empty_lock_text(_KEPT)


@pytest.mark.parametrize(
    "leftover",
    [
        "mcp_servers:\n- notes\n",
        "mcp_configs:\n  notes: {}\n",
        "mcp_target_servers:\n  claude:\n  - notes\n",
        "lsp_servers:\n- pyright\n",
        "local_deployed_files:\n- .claude/skills/s/SKILL.md\n",
        "local_staged_files:\n- .apm/x\n",
    ],
    ids=[
        "mcp-servers",
        "mcp-configs",
        "mcp-target-servers",
        "lsp",
        "local-deployed",
        "local-staged",
    ],
)
def test_a_kept_lock_with_any_leftover_claim_is_not_empty(leftover: str) -> None:
    assert not is_empty_lock_text(_KEPT + leftover)


def test_a_kept_lock_with_a_dependency_row_is_not_empty() -> None:
    assert not is_empty_lock_text(_KEPT.replace("dependencies: []\n", "dependencies:\n- name: a\n"))
