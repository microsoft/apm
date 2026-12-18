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


def test_an_exclusion_applies_to_the_replacement_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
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

    runner = ApmLifecycleRunner((str(apm_binary_path),))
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
