"""``apm audit --ci`` keeps ``dependency-content-hashes`` fail-closed under warn.

Under ``enforcement: warn`` audit downgrades every policy failure to a
warning except the checks in ``FAIL_CLOSED_POLICY_CHECKS``. That guarantee
must not depend on whether an earlier, warn-only dependency check failed
first: the default fail-fast run and ``--no-fail-fast`` reach one verdict.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._policy_scope_kit import (
    PolicyScopeWorld,
    output,
    run_step,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-list.audit_is_the_gate"),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
]

_CHECK = "dependency-content-hashes"


def _policy(path: Path, *, deny: list[str]) -> Path:
    policy: dict[str, object] = {
        "name": "warn-integrity",
        "version": "1.0.0",
        "enforcement": "warn",
        "security": {"integrity": {"require_hashes": True}},
    }
    if deny:
        policy["dependencies"] = {"deny": deny}
    dump_yaml(policy, path)
    return path


def _strip_hash(project: Path, slug: str) -> None:
    lock_path = project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    rows = [row for row in lock["dependencies"] if row["repo_url"] == slug]
    assert len(rows) == 1 and rows[0].pop("content_hash"), rows
    dump_yaml(lock, lock_path)


def _report_cost(project: Path, policy_path: Path, audit_seconds: float) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.parser import load_policy
    from apm_cli.policy.policy_checks import _check_dependency_content_hashes

    policy, _ = load_policy(policy_path)
    start = time.perf_counter()
    lock = LockFile.read(project / "apm.lock.yaml")
    _check_dependency_content_hashes(lock, policy.security.integrity)
    hash_seconds = time.perf_counter() - start
    print(
        f"\n[cost] {_CHECK} alone (lockfile read + check): {hash_seconds * 1000:.2f} ms; "
        f"full `apm audit --ci --no-fail-fast`: {audit_seconds * 1000:.0f} ms"
    )


def test_audit_ci_warn_policy_keeps_content_hash_check_fail_closed_under_fail_fast(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A warn-only denylist hit must not mask the fail-closed content-hash check."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    unhashed = world.publish_package("pkg-a")
    denied = world.publish_package("pkg-b")
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        project = world.consumer(dependencies=[f"{unhashed.slug}#v1.0.0", f"{denied.slug}#v1.0.0"])
        run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="install")
        _strip_hash(project, unhashed.slug)

        policies = world.isolated.work_root
        clean = _policy(policies / "warn-clean.yml", deny=[])
        denying = _policy(policies / "warn-deny.yml", deny=[denied.slug])

        # Control A: no denylist hit -> the fail-closed hash check fails the run.
        control_a = run_step(
            runner,
            ("audit", "--ci", "--policy", str(clean)),
            cwd=project,
            env=env,
            step="control-a",
            expected=1,
        )
        assert _CHECK in output(control_a), output(control_a)

        # Control B: denylist hit, every check runs -> still fails closed.
        start = time.perf_counter()
        control_b = run_step(
            runner,
            ("audit", "--ci", "--no-fail-fast", "--policy", str(denying)),
            cwd=project,
            env=env,
            step="control-b",
            expected=1,
        )
        audit_seconds = time.perf_counter() - start
        assert _CHECK in output(control_b), output(control_b)
        _report_cost(project, denying, audit_seconds)

        # Default (fail-fast): the warn-only denylist failure must not
        # short-circuit the fail-closed hash check into a passing run.
        default = runner.run(
            ("audit", "--ci", "--policy", str(denying)),
            scenario_id="default",
            cwd=project,
            env=env,
        )

    text = output(default)
    assert default.returncode == 1, f"default fail-fast run exited {default.returncode}\n{text}"
    assert _CHECK in text, text
