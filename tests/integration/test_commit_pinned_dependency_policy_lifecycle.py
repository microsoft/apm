"""Commit-pinned dependency allow entries across install, frozen install, and audit."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration._policy_scope_kit import (
    PolicyScopeWorld,
    PublishedPackage,
    output,
    run_step,
    skill_package_tree,
    tree_snapshot,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(os.name == "nt", reason="bash lifecycle commands"),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
]


def _pin(package: PublishedPackage) -> str:
    return f"{package.slug}#{package.commit.sha}"


@pytest.mark.req("req-pl-018")
def test_commit_pins_gate_direct_transitive_install_and_ci_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    transitive = world.publish_package("pkg-transitive")

    source = world.isolated.package_root / "pkg-direct"
    skill_package_tree(source, "pkg-direct")
    write(
        source / "apm.yml",
        "name: pkg-direct\nversion: 1.0.0\n"
        f"dependencies:\n  apm:\n    - {transitive.slug}#v1.0.0\n",
    )
    direct_repo = world.repositories.create("pkg-direct", source_tree=source)
    direct_commit = world.repositories.commit(direct_repo, message="pkg-direct v1.0.0")
    world.repositories.tag(direct_repo, "v1.0.0", direct_commit)
    direct = PublishedPackage("pkg-direct", direct_repo, direct_commit)
    world.packages[direct.name] = direct

    allowed = {
        "name": "contoso-policy",
        "version": "1.0.0",
        "enforcement": "block",
        "dependencies": {"allow": [_pin(direct), _pin(transitive)]},
    }
    world.publish_policy(allowed)
    rejected = world.consumer("rejected", dependencies=[f"{direct.slug}#v1.0.0"])
    project = world.consumer("accepted", dependencies=[f"{direct.slug}#v1.0.0"])
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fixture:
        env = fixture.child_environment(world.git_env())

        wrong_direct = {
            **allowed,
            "dependencies": {
                "allow": [f"{direct.slug}#{'f' * 40}", _pin(transitive)]
            },
        }
        world.publish_policy(wrong_direct)
        world.clear_policy_cache()
        failed = run_step(
            runner,
            ("install",),
            cwd=rejected,
            env=env,
            step="pin-first-install-blocked",
            expected=1,
        )
        assert "dependency-allowlist" in output(failed)
        assert not (rejected / "apm.lock.yaml").exists()
        assert not (rejected / "apm_modules").exists()

        world.publish_policy(allowed)
        world.clear_policy_cache()
        installed = run_step(
            runner, ("install",), cwd=project, env=env, step="pin-install-allowed"
        )
        assert "dependency-allowlist" not in output(installed)

        lock_path = project / "apm.lock.yaml"
        before = tree_snapshot(project)
        wrong_transitive = {
            **allowed,
            "dependencies": {"allow": [_pin(direct), f"{transitive.slug}#{'f' * 40}"]},
        }
        world.publish_policy(wrong_transitive)
        world.clear_policy_cache()
        audit = run_step(
            runner,
            ("audit", "--ci"),
            cwd=project,
            env=env,
            step="pin-audit-transitive-blocked",
            expected=1,
        )
        assert "dependency-allowlist" in output(audit)
        update = run_step(
            runner,
            ("update", "--yes"),
            cwd=project,
            env=env,
            step="pin-update-transitive-blocked",
            expected=1,
        )
        assert "dependency-allowlist" in output(update)
        frozen = run_step(
            runner,
            ("install", "--frozen"),
            cwd=project,
            env=env,
            step="pin-frozen-transitive-blocked",
            expected=1,
        )
        assert "dependency-allowlist" in output(frozen)
        assert tree_snapshot(project) == before
        assert lock_path.exists()
