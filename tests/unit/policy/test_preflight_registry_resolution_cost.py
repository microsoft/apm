"""The policy preflight resolves registries only for a registry_source.require policy (#5779).

PROMISE: P-INV-I7 -- an MCP preflight whose caller passes no registry map
reads the project's registries (apm.yml plus apm config) only when the
policy requires a registry; any other policy pays no extra manifest read.
"""

from __future__ import annotations

import pathlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.install_preflight import run_policy_preflight
from apm_cli.policy.mcp_version_pinning import McpPolicySubjects
from apm_cli.policy.schema import ApmPolicy, RegistrySourcePolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.parametrize(("require", "probes"), [((), 1), (("corp",), 2)])
def test_manifest_is_read_for_registries_only_under_require(
    monkeypatch: pytest.MonkeyPatch, require: tuple[str, ...], probes: int
) -> None:
    """One apm.yml probe is the fetch-failure default; a second only under require."""
    root = Path("/nonexistent-apm-preflight/project")
    manifest = str(root / "apm.yml")
    seen: list[str] = []
    is_file = pathlib.Path.is_file

    def counting_is_file(self: Path, *args: object, **kwargs: object) -> bool:
        seen.append(str(self))
        return is_file(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "is_file", counting_is_file)
    policy = ApmPolicy(enforcement="warn", registry_source=RegistrySourcePolicy(require=require))
    fetch = PolicyFetchResult(policy=policy, source="org:t/.github", outcome="found")

    run_policy_preflight(
        project_root=root,
        apm_deps=[],
        mcp_deps=McpPolicySubjects([], []),
        logger=MagicMock(),
        fetch_result=fetch,
    )

    assert seen.count(manifest) == probes, seen
