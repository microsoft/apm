"""APMLifecycle: ``apm audit --ci`` replays bin/ files as the install deployed them (#7286).

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` agree on
the same tree: after ``apm install --trust-bin`` deploys a package's ``bin/``
files and the lockfile records them, the audit's drift replay takes that
``bin/`` posture from the lockfile, so the files are compared with the package
source instead of reported as orphaned (source:
docs/src/content/docs/reference/cli/audit.md, "Drift replay";
src/apm_cli/install/drift.py run_replay).
PROMISE: P-INV-I1 -- the lockfile matches the deployed files: a changed
``bin/`` file, or one the lockfile does not record, is still reported.
CELL: OP=install,audit --ci SRC=git PRIM=skill+bin SCOPE=project TGT=claude,codex
GATE={no flag, --trust-bin, org deny}
OWNER: install/drift_replay_support.py ``recorded_bin_posture``.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._policy_scope_kit import (
    PolicyScopeWorld,
    PublishedPackage,
    output,
    run_step,
    tree_snapshot,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
    pytest.mark.promise("P-INV-I3", "P-INV-I1"),
]

_PACKAGE = "pkg-tool"
_POLICY = {"name": "contoso-policy", "version": "1.0.0", "enforcement": "block"}


def _publish_tool_skill(world: PolicyScopeWorld) -> PublishedPackage:
    """A Claude skill that ships a CLI under bin/, as the reported package does."""
    source = world.isolated.package_root / _PACKAGE
    write(
        source / "SKILL.md",
        f"---\nname: {_PACKAGE}\ndescription: A skill with a CLI\n---\n# {_PACKAGE}\n"
        "Run bin/tool.sh.\n",
    )
    write(source / "bin" / "tool.sh", "#!/bin/sh\necho tool\n")
    write(source / "bin" / "lib" / "helper.mjs", "export const x = 1;\n")
    repository = world.repositories.create(_PACKAGE, source_tree=source)
    commit = world.repositories.commit(repository, message=f"{_PACKAGE} v1.0.0")
    world.repositories.tag(repository, "v1.0.0", commit)
    published = PublishedPackage(name=_PACKAGE, repository=repository, commit=commit)
    world.packages[_PACKAGE] = published
    return published


@contextlib.contextmanager
def _project(
    tmp_path: Path, apm_binary_path: Path
) -> Iterator[tuple[PolicyScopeWorld, Path, Callable[..., CommandResult]]]:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy(_POLICY)
    package = _publish_tool_skill(world)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)
    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        project = world.consumer(
            dependencies=(f"{package.slug}#v1.0.0",), targets=("claude", "codex")
        )

        def apm(*args: str, expected: int = 0, step: str) -> CommandResult:
            result = run_step(runner, args, cwd=project, env=env, step=step, expected=expected)
            for stream in (result.stdout, result.stderr):
                assert stream.isascii(), output(result)
            return result

        yield world, project, apm


def _bin_files(project: Path) -> list[str]:
    """Every deployed file under a bin/ folder, outside apm_modules and .git."""
    found = []
    for path in sorted(project.rglob("*")):
        rel = path.relative_to(project)
        if rel.parts[0] in ("apm_modules", ".git") or not path.is_file():
            continue
        if "bin" in rel.parts[:-1]:
            found.append(rel.as_posix())
    return found


def _orphaned(result: CommandResult) -> list[str]:
    return [line for line in output(result).splitlines() if "orphaned" in line]


def test_audit_ci_passes_after_an_install_that_deployed_the_bin_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    with _project(tmp_path, apm_binary_path) as (_world, project, apm):
        apm("install", "--trust-bin", step="install")
        deployed = _bin_files(project)
        assert any(p.endswith("bin/tool.sh") for p in deployed), deployed
        before = tree_snapshot(project)

        audited = apm("audit", "--ci", step="audit")

        assert audited.returncode == 0
        assert _orphaned(audited) == [], output(audited)
        assert tree_snapshot(project) == before, "audit must not write"
        # I3: a frozen install with the same posture agrees and changes nothing.
        apm("install", "--frozen", "--trust-bin", step="frozen")
        assert tree_snapshot(project) == before
        again = apm("audit", "--ci", step="audit-after-frozen")
        assert _orphaned(again) == [], output(again)


def test_an_install_without_the_flag_deploys_no_bin_files_and_audits_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the default non-interactive posture is unchanged."""
    with _project(tmp_path, apm_binary_path) as (_world, project, apm):
        apm("install", step="install")
        assert _bin_files(project) == []

        audited = apm("audit", "--ci", step="audit")

        assert audited.returncode == 0
        assert _orphaned(audited) == [], output(audited)
        assert _bin_files(project) == []


def test_a_changed_bin_file_still_fails_the_audit_and_is_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    with _project(tmp_path, apm_binary_path) as (_world, project, apm):
        apm("install", "--trust-bin", step="install")
        (changed,) = [p for p in _bin_files(project) if p.startswith(".claude/") and "tool.sh" in p]
        (project / changed).write_text("#!/bin/sh\necho changed\n", encoding="utf-8")

        audited = apm("audit", "--ci", expected=1, step="audit")

        assert audited.returncode == 1
        assert changed in output(audited), output(audited)


def _drop_path(node, suffix: str):
    """*node* with every lockfile entry naming a path ending in *suffix* removed."""
    if isinstance(node, dict):
        return {
            key: _drop_path(value, suffix)
            for key, value in node.items()
            if not (isinstance(key, str) and key.endswith(suffix))
        }
    if isinstance(node, list):
        kept = []
        for item in node:
            if isinstance(item, str) and item.endswith(suffix):
                continue
            if isinstance(item, dict) and any(
                isinstance(value, str) and value.endswith(suffix) for value in item.values()
            ):
                continue
            kept.append(_drop_path(item, suffix))
        return kept
    return node


def test_a_bin_file_the_lockfile_does_not_record_is_still_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    with _project(tmp_path, apm_binary_path) as (_world, project, apm):
        apm("install", "--trust-bin", step="install")
        lock_path = project / "apm.lock.yaml"
        dump_yaml(_drop_path(load_yaml(lock_path), "bin/lib/helper.mjs"), lock_path)
        assert "helper.mjs" not in lock_path.read_text(encoding="utf-8")

        audited = apm("audit", "--ci", expected=1, step="audit")

        assert audited.returncode == 1
        assert "bin/lib/helper.mjs" in output(audited), output(audited)


def test_an_org_policy_that_denies_the_bin_files_still_fails_the_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    with _project(tmp_path, apm_binary_path) as (world, project, apm):
        apm("install", "--trust-bin", step="install")
        deployed = _bin_files(project)
        world.publish_policy({**_POLICY, "bin_deploy": {"deny": [f"contoso/{_PACKAGE}"]}})
        world.clear_policy_cache()

        audited = apm("audit", "--ci", expected=1, step="audit")

        assert audited.returncode == 1
        assert any(path in output(audited) for path in deployed), output(audited)
