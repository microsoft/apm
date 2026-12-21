"""A ``skills: {exclude}`` dependency keeps its exclusion through ``replace:`` (#3203, PR #7045)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1"),
]

_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)
_UPSTREAM = "https://github.com/apm-replacement-fixture/base"
_FORK = "https://github.com/apm-replacement-fixture/fork"
_FLAGS = ("--no-policy", "--target", "claude", "--parallel-downloads", "0")


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name}.\n---\n\n{name}\n"


def _replaced_consumer(tmp_path: Path, apm_binary_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    upstream = sources.create("base", targets=("claude",))
    fork_source = sources.create("fork", targets=("claude",))
    for package, names in (
        (upstream, ("lint", "build")),
        (fork_source, ("lint", "build", "extra")),
    ):
        for name in names:
            sources.add_skill(package, name, _skill(name))
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    origin = repositories.create("base", source_tree=upstream.root)
    base_sha = repositories.commit(origin, message="base").sha
    fork = repositories.create("fork", source_tree=fork_source.root)
    fork_sha = repositories.commit(fork, message="fork").sha
    environment = repositories.url_rewrite_subprocess_env_many(((origin, _UPSTREAM), (fork, _FORK)))
    environment["APM_POLICY_DISABLE"] = "1"
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer",
        dependencies=({"git": _UPSTREAM, "ref": base_sha, "skills": {"exclude": ["lint"]}},),
        targets=("claude",),
    )
    manifest = load_yaml(consumer.manifest_path)
    manifest["$schema"] = _SCHEMA
    manifest["replace"] = [{"for": {"git": _UPSTREAM}, "with": {"git": _FORK, "ref": fork_sha}}]
    dump_yaml(manifest, consumer.manifest_path)

    return consumer, environment, ApmLifecycleRunner((str(apm_binary_path),)), sources


def test_an_exclusion_applies_to_the_replacement_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    consumer, environment, runner, _ = _replaced_consumer(tmp_path, apm_binary_path)
    result = runner.run(("install", *_FLAGS), cwd=consumer.root, env=environment)
    assert result.returncode == 0, result.stdout + result.stderr
    skills = consumer.root / ".claude" / "skills"
    assert sorted(p.name for p in skills.iterdir()) == ["build", "extra"]
    (row,) = load_yaml(consumer.root / "apm.lock.yaml")["dependencies"]
    assert row["skill_exclude"] == ["lint"]
    assert row["replacement"]["requests"][0]["skills"] == {"exclude": ["lint"]}

    again = runner.run(("install", *_FLAGS, "--frozen"), cwd=consumer.root, env=environment)
    assert again.returncode == 0, again.stdout + again.stderr
    assert sorted(p.name for p in skills.iterdir()) == ["build", "extra"]


def _installed_replacement(tmp_path: Path, apm_binary_path: Path):
    consumer, environment, runner, sources = _replaced_consumer(tmp_path, apm_binary_path)
    result = runner.run(("install", *_FLAGS), cwd=consumer.root, env=environment)
    assert result.returncode == 0, result.stdout + result.stderr
    return consumer, environment, runner, sources


def test_a_replaced_exclusion_locks_the_kept_list(tmp_path: Path, apm_binary_path: Path) -> None:
    consumer, _, _, _ = _installed_replacement(tmp_path, apm_binary_path)
    (row,) = load_yaml(consumer.root / "apm.lock.yaml")["dependencies"]
    assert row["skill_subset"] == ["build", "extra"]


def test_a_replaced_exclusion_passes_audit_ci(tmp_path: Path, apm_binary_path: Path) -> None:
    consumer, environment, runner, _ = _installed_replacement(tmp_path, apm_binary_path)
    audit = runner.run(("audit", "--ci"), cwd=consumer.root, env=environment)
    assert audit.returncode == 0, audit.stdout + audit.stderr


def test_uninstalling_another_dependency_keeps_the_replaced_exclusion(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    consumer, environment, runner, sources = _installed_replacement(tmp_path, apm_binary_path)
    other = sources.create("other", targets=("claude",))
    sources.add_skill(other, "extra-other", _skill("extra-other"))
    manifest = load_yaml(consumer.manifest_path)
    manifest["dependencies"]["apm"].append({"path": str(other.root)})
    dump_yaml(manifest, consumer.manifest_path)
    added = runner.run(("install", *_FLAGS), cwd=consumer.root, env=environment)
    assert added.returncode == 0, added.stdout + added.stderr
    removed = runner.run(
        ("uninstall", str(other.root)), cwd=consumer.root, env=environment
    )
    assert removed.returncode == 0, removed.stdout + removed.stderr
    skills = consumer.root / ".claude" / "skills"
    assert sorted(p.name for p in skills.iterdir()) == ["build", "extra"]
