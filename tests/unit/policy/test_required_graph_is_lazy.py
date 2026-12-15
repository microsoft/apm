"""The install-side require graph is built only when policy requires something (#6018).

Every install, update and MCP gate hands the preflight a builder; the lock read
and the evidence walk run only under an enforced policy with
``dependencies.require`` or ``executables.require``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from apm_cli.install.errors import PolicyViolationError
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.install_preflight import (
    RequiredGraphSubjects,
    RequireOnlySubjects,
    run_policy_preflight,
)
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy, ExecutablesPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]


@pytest.mark.parametrize("subjects", ["require-only", "required-graph"])
@pytest.mark.parametrize(
    ("dependencies", "executables", "graph", "built", "blocked"),
    [
        pytest.param({}, {}, None, 0, False, id="no-require"),
        pytest.param({"require": ()}, {}, None, 0, False, id="empty-require"),
        pytest.param({"require": ("acme/needed",)}, {}, ["acme/needed"], 1, False, id="met"),
        pytest.param({"require": ("acme/needed",)}, {}, [], 1, True, id="unmet"),
        pytest.param({"require": ("acme/needed",)}, {}, [], 1, "warn", id="unmet-warn"),
        pytest.param({}, {"require": ("acme/exec",)}, [], 1, False, id="executables"),
    ],
)
def test_the_required_graph_is_built_only_when_policy_requires_something(
    tmp_path: Path,
    subjects: str,
    dependencies: dict,
    executables: dict,
    graph: list[str] | None,
    built: int,
    blocked: bool | str,
) -> None:

    calls: list[int] = []

    def build() -> list[DependencyReference]:
        # No lock read and no walk unless a require check reads the graph (#6018).
        assert graph is not None, "graph built under a policy that requires nothing"
        calls.append(1)
        return [DependencyReference.parse(name) for name in graph]

    policy = ApmPolicy(
        enforcement="warn" if blocked == "warn" else "block",
        dependencies=DependencyPolicy(**dependencies),
        executables=ExecutablesPolicy(**executables),
    )
    found = PolicyFetchResult(
        policy=policy, source="org:acme/.github", cached=False, outcome="found"
    )
    apm_deps = (
        RequireOnlySubjects(build)
        if subjects == "require-only"
        else RequiredGraphSubjects((), build)
    )

    logger = Mock()

    def preflight() -> object:
        return run_policy_preflight(
            project_root=tmp_path, apm_deps=apm_deps, logger=logger, fetch_result=found
        )

    if blocked == "warn":
        # warn still judges require and reports it once, never silently (I7).
        preflight()
        warned = [call.kwargs for call in logger.policy_violation.call_args_list]
        assert [(w["rule"], w["severity"]) for w in warned] == [("required-packages", "warn")]
    elif blocked:
        with pytest.raises(PolicyViolationError) as refused:
            preflight()
        failed = [check.name for check in refused.value.audit_result.failed_checks]
        assert failed == ["required-packages"]
    else:
        preflight()
    assert len(calls) == built
