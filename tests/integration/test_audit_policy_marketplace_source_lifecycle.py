"""``apm audit --ci`` judges a marketplace dependency by its verified source (#6611).

PROMISE: P-LAW-outcome.status_matches_state -- under one policy, ``apm install``
and ``apm audit --ci`` give the same ``dependencies.allow`` answer for a
marketplace dependency: both judge the verified Git source recorded in
``apm.lock.yaml``, never the synthetic ``_marketplace/<marketplace>/<package>``
identity of the declaration (the audit side of #6321).
CELL: OP=install,audit --ci SRC=marketplace(git-subdir) PRIM=skill SCOPE=project
POLICY=dependencies.allow{verified source allowed, verified source excluded}
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_HOST = "git.example.invalid"
_REMOTE = f"https://{_HOST}/acme/skills"
_SUBDIR = "packages/review"
_SOURCE = f"{_HOST}/acme/skills/{_SUBDIR}"
_CATALOG = "acme"
_NAME = "review"
_SKILL = "---\nname: review\ndescription: Review fixture\n---\nRELEASE=1.0.0\n"


def _output(result: CommandResult) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


class _World:
    """A project that installs ``review`` through the ``acme`` marketplace."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        repositories = LocalGitRepositoryFactory(
            isolated.repository_root, env=isolated.subprocess_env()
        )
        repository = repositories.create("skills")
        package = repository.worktree / _SUBDIR
        skill = package / "skills" / _NAME / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(_SKILL, encoding="utf-8")
        dump_yaml({"name": _NAME, "version": "1.0.0"}, package / "apm.yml")
        repositories.tag(
            repository, "review-v1.0.0", repositories.commit(repository, message="publish")
        )
        self.env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
        self.catalog = isolated.work_root / "catalog"
        self.catalog.mkdir()
        source = {"source": "git-subdir", "url": _REMOTE, "path": _SUBDIR}
        plugin = {"name": _NAME, "source": {**source, "tag_pattern": "review-v{version}"}}
        (self.catalog / "marketplace.json").write_text(
            json.dumps({"name": _CATALOG, "plugins": [plugin]}), encoding="utf-8"
        )
        self.consumer = LocalPackageFactory(isolated.work_root).create(
            "consumer",
            dependencies=({"name": _NAME, "marketplace": _CATALOG, "version": "^1.0.0"},),
            targets=("copilot",),
        )
        self.root = isolated.work_root
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        added = self.run("marketplace", "add", str(self.catalog), "--name", _CATALOG)
        assert added.returncode == 0, _output(added)

    def policy(self, name: str, rule: str, pattern: str) -> Path:
        path = self.root / f"{name}.yml"
        dump_yaml(
            {
                "name": "acme-policy",
                "version": "1.0.0",
                "enforcement": "block",
                "dependencies": {rule: [pattern]},
            },
            path,
        )
        return path

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.consumer.root, env=self.env)


def test_audit_ci_admits_the_verified_source_install_admitted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    allowed = world.policy("allowed", "allow", f"{_HOST}/acme/**")
    installed = world.run("install", "--parallel-downloads", "0", "--policy", str(allowed))
    assert installed.returncode == 0, _output(installed)

    audit = world.run("audit", "--ci", "--policy", str(allowed))

    output = _output(audit)
    assert audit.returncode == 0, output
    assert "not in allowed sources" not in output, output
    assert "_marketplace/" not in output, output


@pytest.mark.parametrize(
    ("rule", "pattern", "reason"),
    [
        ("allow", f"{_HOST}/other/**", "not in allowed sources"),
        ("deny", f"{_HOST}/acme/**", "denied by pattern"),
    ],
    ids=["allow-excludes", "deny"],
)
def test_install_and_audit_ci_both_refuse_a_disallowed_verified_source(
    tmp_path: Path, apm_binary_path: Path, rule: str, pattern: str, reason: str
) -> None:
    """Negative control: a verified source the allow list excludes, or a deny names, is
    refused by both, each naming the verified source."""
    world = _World(tmp_path, apm_binary_path)
    allowed = world.policy("allowed", "allow", f"{_HOST}/acme/**")
    installed = world.run("install", "--parallel-downloads", "0", "--policy", str(allowed))
    assert installed.returncode == 0, _output(installed)
    refusing = world.policy("refusing", rule, pattern)

    refused = world.run("install", "--parallel-downloads", "0", "--policy", str(refusing))
    audit = world.run("audit", "--ci", "--policy", str(refusing))

    for result in (refused, audit):
        output = _output(result)
        assert result.returncode == 1, output
        assert _SOURCE in output and reason in output, output
        assert "_marketplace/" not in output, output
